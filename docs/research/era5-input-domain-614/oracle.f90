! Direct driver of the unmodified FLEXPART 11.2 for the humidity question of #614.
!
! It reads real prepared analyses with gridcheck_ecmwf and readwind_ecmwf, then runs the two routines
! that getfields runs next: calcpar and verttransform_ecmwf. It has no reader, clamp, height, density
! or boundary-layer formula. In the chain mode it only overwrites named cells of qvh AFTER the
! original reader, to see what the later routines would do with values that the reader removes.
!
!   reader <dir/> <file> <cells>            what readwind_ecmwf stores
!   chain  <dir/> <file> <cells> <case>     the later routines, compared with the untouched reader state
!
! <cells>: one line "x y ecmwf_level value" for each cell, x and y from the south-west corner.
program humidity_oracle
  use, intrinsic :: ieee_arithmetic
  use com_mod
  use par_mod, only: numpf
  use class_gribfile_mod, only: GRIBFILE_CENTRE_ECMWF
  use windfields_mod
  use getfields_mod, only: alloc_getfields, uuh, vvh, wwh, pvh
  use verttransform_mod, only: verttransform_ecmwf
  implicit none
  interface
    subroutine calcpar(n) bind(c, name='__getfields_mod_MOD_calcpar')
      integer :: n
    end subroutine calcpar
  end interface
  integer, parameter :: most=64, boundary_layer_top=25
  integer :: cells, x(most), y(most), k(most), level, unit_in, status, i, c
  real :: value(most)
  real, allocatable :: reader_q(:,:,:)
  real, allocatable, dimension(:,:,:) :: b_uvz, b_wz, b_rho, b_drho, b_ww, b_uu, b_vv, b_tt, b_qv, b_prs, b_pv
  real, allocatable, dimension(:,:) :: b_hmix, b_wstar, b_ustar, b_oli, b_trop
  real, allocatable :: b_height(:)
  character(len=512) :: mode, directory, file, cell_file, name

  call get_command_argument(1, mode); call get_command_argument(2, directory)
  call get_command_argument(3, file); call get_command_argument(4, cell_file)
  call get_command_argument(5, name)
  open(newunit=unit_in, file=trim(cell_file), status='old')
  cells=0
  do
    read(unit_in,*,iostat=status) x(cells+1), y(cells+1), level, value(cells+1)
    if (status/=0) exit
    cells=cells+1
    k(cells)=level
  enddo
  close(unit_in)

  if (numpf/=1) error stop 'unexpected original configuration'
  ideltas=1; nxshift=0; numbnests=0; nxmaxn=0; nymaxn=0; ipin=0; loutrestart=-1
  lcw=.false.; lcwsum=.false.; numthreads=1; nspec=1; maxspec=1
  DRYDEP=.false.; mdomainfill=0; lsubgrid=0; metdata_format=GRIBFILE_CENTRE_ECMWF
  path(3)=trim(directory); length(3)=len_trim(directory)
  allocate(wfname(1)); wfname(1)=trim(file)
  call gridcheck_ecmwf
  if (lprecint) error stop 'unexpected precipitation layout'
  k(1:cells)=nlev_ec-k(1:cells)+2            ! windfields_mod.f90:2027
  call alloc_com
  call alloc_getfields
  uuh=0.; vvh=0.; wwh=0.; pvh=0.
  call readwind_ecmwf(1, 1, uuh, vvh, wwh)
  print '(a,4(1x,i0))', 'GRID', nx, ny, nuvz, nwz
  associate (q => qvh(0:nxmin1,0:nymin1,1:nuvz,1))
    print '(a,3(1x,i0),2(1x,es15.8))', 'STORED negative,non_finite,above_one', count(q<0.), &
      count(.not.ieee_is_finite(q)), count(q>1.), minval(q, mask=ieee_is_finite(q)), maxval(q, mask=ieee_is_finite(q))
  end associate
  do c=1,cells
    print '(a,3(1x,i0),1x,es15.8,1x,z8.8)', 'CELL', x(c), y(c), k(c), qvh(x(c),y(c),k(c),1), qvh(x(c),y(c),k(c),1)
  enddo
  if (mode=='reader') stop

  allocate(reader_q, source=qvh(:,:,:,1))
  call run
  call keep
  do c=1,cells
    if (any(x(:c-1)==x(c) .and. y(:c-1)==y(c))) cycle
    print '(a,2(1x,i0),*(1x,z8.8))', 'HEIGHTS', x(c), y(c), (etauvheight(x(c),y(c),i,1), i=nuvz,2,-1)
  enddo
  call report('reader')
  if (name=='boundary-layer-negative') then
    ! The control has zero in the same cells, as the reader would store.
    call boundary_layer(0.); call run; call keep
    call boundary_layer(minval(value(:cells)))
  else
    do c=1,cells
      select case (trim(name))
        case ('zero');               qvh(x(c),y(c),k(c),1)=0.
        case ('observed-negative');  qvh(x(c),y(c),k(c),1)=value(c)
        case ('positive-magnitude'); qvh(x(c),y(c),k(c),1)=abs(value(c))
        case ('small-positive');     qvh(x(c),y(c),k(c),1)=1.e-9
        case ('invalid-minus-0.01'); qvh(x(c),y(c),k(c),1)=-0.01
        case ('invalid-minus-2');    qvh(x(c),y(c),k(c),1)=-2.
        case ('invalid-nan');        qvh(x(c),y(c),k(c),1)=ieee_value(0., ieee_quiet_nan)
        case ('invalid-9999');       qvh(x(c),y(c),k(c),1)=9999.
        case default; error stop 'unknown case'
      end select
    enddo
  endif
  call run
  call report(trim(name))

contains

  subroutine boundary_layer(q)
    ! The lowest model levels of the listed columns and the artificial ground level.
    real, intent(in) :: q
    qvh(:,:,:,1)=reader_q
    do c=1,cells
      qvh(x(c),y(c),1:boundary_layer_top,1)=q
    enddo
  end subroutine

  subroutine run
    call calcpar(1)
    call verttransform_ecmwf(1, uuh, vvh, wwh, pvh)
  end subroutine

  subroutine keep
    b_height=height(1:nz)
    b_uvz=etauvheight(0:nxmin1,0:nymin1,1:nuvz,1); b_wz=etawheight(0:nxmin1,0:nymin1,1:nwz,1)
    b_rho=rho(0:nxmin1,0:nymin1,1:nz,1); b_drho=drhodz(0:nxmin1,0:nymin1,1:nz,1)
    b_ww=ww(0:nxmin1,0:nymin1,1:nz,1); b_uu=uu(0:nxmin1,0:nymin1,1:nz,1); b_vv=vv(0:nxmin1,0:nymin1,1:nz,1)
    b_tt=tt(0:nxmin1,0:nymin1,1:nz,1); b_qv=qv(0:nxmin1,0:nymin1,1:nz,1); b_prs=prs(0:nxmin1,0:nymin1,1:nz,1)
    b_pv=pv(0:nxmin1,0:nymin1,1:nz,1)
    b_hmix=hmix(0:nxmin1,0:nymin1,1,1); b_wstar=wstar(0:nxmin1,0:nymin1,1,1)
    b_ustar=ustar(0:nxmin1,0:nymin1,1,1); b_oli=oli(0:nxmin1,0:nymin1,1,1)
    b_trop=tropopause(0:nxmin1,0:nymin1,1,1)
  end subroutine

  subroutine report(label)
    character(len=*), intent(in) :: label
    if (any(height(1:nz)/=b_height)) error stop 'the common heights moved'
    call compare(label, 'model_level_height_m', etauvheight(0:nxmin1,0:nymin1,1:nuvz,1), b_uvz)
    call compare(label, 'interface_height_m', etawheight(0:nxmin1,0:nymin1,1:nwz,1), b_wz)
    call compare(label, 'air_density_kg_m3', rho(0:nxmin1,0:nymin1,1:nz,1), b_rho)
    call compare(label, 'density_gradient_kg_m4', drhodz(0:nxmin1,0:nymin1,1:nz,1), b_drho)
    call compare(label, 'vertical_wind_m_s', ww(0:nxmin1,0:nymin1,1:nz,1), b_ww)
    call compare(label, 'wind_u_m_s', uu(0:nxmin1,0:nymin1,1:nz,1), b_uu)
    call compare(label, 'wind_v_m_s', vv(0:nxmin1,0:nymin1,1:nz,1), b_vv)
    call compare(label, 'temperature_k', tt(0:nxmin1,0:nymin1,1:nz,1), b_tt)
    call compare(label, 'specific_humidity', qv(0:nxmin1,0:nymin1,1:nz,1), b_qv)
    call compare(label, 'pressure_pa', prs(0:nxmin1,0:nymin1,1:nz,1), b_prs)
    call compare(label, 'potential_vorticity', pv(0:nxmin1,0:nymin1,1:nz,1), b_pv)
    call compare(label, 'mixing_height_m', reshape(hmix(0:nxmin1,0:nymin1,1,1),[nx,ny,1]), reshape(b_hmix,[nx,ny,1]))
    call compare(label, 'convective_velocity_m_s', reshape(wstar(0:nxmin1,0:nymin1,1,1),[nx,ny,1]), reshape(b_wstar,[nx,ny,1]))
    call compare(label, 'friction_velocity_m_s', reshape(ustar(0:nxmin1,0:nymin1,1,1),[nx,ny,1]), reshape(b_ustar,[nx,ny,1]))
    call compare(label, 'inverse_obukhov_1_m', reshape(oli(0:nxmin1,0:nymin1,1,1),[nx,ny,1]), reshape(b_oli,[nx,ny,1]))
    call compare(label, 'tropopause_m', reshape(tropopause(0:nxmin1,0:nymin1,1,1),[nx,ny,1]), reshape(b_trop,[nx,ny,1]))
  end subroutine

  subroutine compare(label, quantity, now, before)
    character(len=*), intent(in) :: label, quantity
    real, intent(in) :: now(:,:,:), before(:,:,:)
    integer :: changed, bad
    logical, allocatable :: usable(:,:,:)
    usable=ieee_is_finite(now) .and. ieee_is_finite(before)
    changed=count(transfer(now,0,size(now))/=transfer(before,0,size(before)))
    bad=count(.not.ieee_is_finite(now))
    print '(a,1x,a,1x,a,3(1x,i0),2(1x,es12.5))', 'RESULT', label, quantity, size(now), changed, bad, &
      maxval(abs(real(now,8)-real(before,8)), mask=usable), &
      maxval(abs(real(now,8)-real(before,8))/max(abs(real(before,8)),1.d-300), mask=usable .and. now/=before)
  end subroutine
end program humidity_oracle
