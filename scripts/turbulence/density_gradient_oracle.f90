! Direct driver of the unmodified FLEXPART 11.2 air density and density gradient (#625).
!
! It contains no density, gradient or interpolation formula. Every value comes from
! verttransform_ecmwf, verttransform_ecmwf_heights, interpol_pbl, interpol_pbl_misslev,
! interpol_pbl_short and turbulence_pbl. The driver only fills the module state that the original
! reader fills, and forms rhograd/rhoa as a control of the division in turbulence_pbl.
!
!   columns <input> <output>              a reduced grid of prescribed columns
!   grid <reader dir> <queries> <output dir>
!                                         the two prepared analyses on their complete grid. It writes
!                                         the input and the output of every reduced real case.
program density_gradient_oracle
  use par_mod, only: numpf
  use com_mod, only: path, length, ideltas, nxshift, numbnests, nxmaxn, nymaxn, lprecint, ipin, &
    loutrestart, lcw, lcwsum, memind, memtime, numthreads, xglobal, sglobal, nglobal, &
    turbswitch, cblflag, ifine, fine, rannumb, log_interpol
  use point_mod, only: grid_dx => dx, grid_dy => dy, grid_xlon0 => xlon0, grid_ylat0 => ylat0
  use windfields_mod, only: gridcheck_ecmwf, readwind_ecmwf, alloc_windfields, alloc_fixedfields, &
    wfname, nxmax, nymax, nuvzmax, nwzmax, nzmax, nx, ny, nz, nxfield, nxmin1, nymin1, nuvz, nwz, &
    nmixz, dxconst, dyconst, height, akm, bkm, akz, bkz, aknew, bknew, tt2, td2, ps, tth, qvh, &
    etauvheight, rho, drhodz, lsprec, convprec, ustar, wstar, oli
  use verttransform_mod, only: verttransform_ecmwf, verttransform_ecmwf_heights
  use interpol_mod, only: alloc_interpol, init_interpol, interpol_pbl, interpol_pbl_misslev, &
    interpol_pbl_short, find_z_level_meters, indzindicator, indz
  use particle_mod, only: part, set_z
  use turbulence_mod, only: turbulence_pbl, h, zeta
  implicit none
  integer, parameter :: columns_x=3, columns_y=2
  integer :: interval, points, levels, memory
  integer, allocatable :: point_time(:), level_index(:)
  real, allocatable :: point_x(:), point_y(:), level_fraction(:)
  real :: state_ustar, state_wstar, state_oli, state_h, state_z, state_dt
  real, allocatable :: native(:,:,:), motion(:,:,:), rhoh(:,:,:,:), prsh(:,:,:), pinmconv(:,:,:)
  real, allocatable :: uvz(:,:,:), wz(:,:,:)
  character(len=1024) :: mode, first, second, third

  call get_command_argument(1, mode)
  call get_command_argument(2, first)
  call get_command_argument(3, second)
  call get_command_argument(4, third)
  if (numpf/=1 .or. log_interpol) error stop 'unexpected original configuration'
  numbnests=0; nxmaxn=0; nymaxn=0; ipin=0; loutrestart=-1; lcw=.false.; lcwsum=.false.; numthreads=1
  if (mode=='columns') then
    call run_columns
  else if (mode=='grid') then
    call run_grid
  else
    error stop 'unknown mode'
  endif

contains

  subroutine read_queries(unit_in)
    integer, intent(in) :: unit_in
    integer :: i
    read(unit_in,*) interval, state_ustar, state_wstar, state_oli, state_h, state_z, state_dt
    read(unit_in,*) points, levels
    allocate(point_time(points), point_x(points), point_y(points), level_index(levels), level_fraction(levels))
    do i=1,points
      read(unit_in,*) point_time(i), point_x(i), point_y(i)
    enddo
    do i=1,levels
      read(unit_in,*) level_index(i), level_fraction(i)
    enddo
  end subroutine

  subroutine run_columns
    integer :: unit_in, unit_out, layers, i, j, k, columns(2)
    open(newunit=unit_in, file=trim(first), status='old', action='read')
    call read_queries(unit_in)
    read(unit_in,*) columns, layers
    nx=columns(1); ny=columns(2); nxmax=nx; nymax=ny; nxfield=nx; nxmin1=nx-1; nymin1=ny-1
    nz=layers+1; nuvz=nz; nwz=nz; nzmax=nz; nuvzmax=nz; nwzmax=nz
    xglobal=.false.; sglobal=.false.; nglobal=.false.
    ! The grid distances enter only the vertical wind, which is zero here.
    grid_dx=1.; grid_dy=1.; grid_xlon0=0.; grid_ylat0=0.; dxconst=1./111200.; dyconst=1./111200.
    call alloc_fixedfields
    call alloc_windfields
    lsprec=0.; convprec=0.
    ! windfields_mod.f90:733-779: surface first, artificial ground level, layer means.
    do k=1,nwz
      read(unit_in,*) akm(k), bkm(k)
    enddo
    akz(1)=0.; bkz(1)=1.
    do k=1,layers
      akz(k+1)=0.5*(akm(k+1)+akm(k)); bkz(k+1)=0.5*(bkm(k+1)+bkm(k))
    enddo
    aknew(1:nz)=akz(1:nz); bknew(1:nz)=bkz(1:nz)
    allocate(native(0:nxmax-1,0:nymax-1,nuvzmax), motion(0:nxmax-1,0:nymax-1,nwzmax))
    native=0.; motion=0.
    do memory=1,2
      do j=0,nymin1
        do i=0,nxmin1
          read(unit_in,*) ps(i,j,1,memory), tt2(i,j,1,memory), td2(i,j,1,memory)
          do k=2,nz
            read(unit_in,*) tth(i,j,k,memory), qvh(i,j,k,memory)
          enddo
          ! windfields_mod.f90:2446-2451: the artificial ground level.
          tth(i,j,1,memory)=tt2(i,j,1,memory); qvh(i,j,1,memory)=qvh(i,j,2,memory)
        enddo
      enddo
      call transform(native, native, motion, native)
    enddo
    close(unit_in)
    open(newunit=unit_out, file=trim(second), status='new', action='write')
    call observe(unit_out, [((i,i=0,nx-1),j=0,ny-1)], [((j,i=0,nx-1),j=0,ny-1)], nx, merge(1.,0.,nx==columns_x), 0.)
    close(unit_out)
  end subroutine

  subroutine run_grid
    character(len=10), parameter :: members(2)=['1994102321','1994102400']
    character(len=16), parameter :: names(2)=['real-lowland    ','real-relief     ']
    integer :: unit_in, unit_out, i, j, k, m, case_number, reference(2), cell(2)
    real :: spread, best
    real, allocatable :: u(:,:,:), v(:,:,:), w(:,:,:), pv(:,:,:)
    ideltas=1; nxshift=0
    path(3)=trim(first)//'/'; length(3)=len_trim(path(3))
    allocate(wfname(2))
    do m=1,2
      wfname(m)=members(m)//'/complete.grib'
    enddo
    call gridcheck_ecmwf
    if (lprecint) error stop 'unexpected precipitation layout'
    allocate(u(0:nxmax-1,0:nymax-1,nuvzmax), v(0:nxmax-1,0:nymax-1,nuvzmax), &
      w(0:nxmax-1,0:nymax-1,nwzmax), pv(0:nxmax-1,0:nymax-1,nuvzmax))
    pv=0.
    do memory=1,2
      call readwind_ecmwf(memory, memory, u, v, w)
      call transform(u, v, w, pv)
    enddo
    open(newunit=unit_in, file=trim(second), status='old', action='read')
    call read_queries(unit_in)
    close(unit_in)
    reference=-1
    search: do j=0,nymin1
      do i=0,nxmin1
        if (ps(i,j,1,1)>100000.) then
          reference=[i,j]
          exit search
        endif
      enddo
    enddo search
    if (any(reference<0)) error stop 'no reference column'
    if (any(etauvheight(reference(1),reference(2),1:nz,1)/=height(1:nz))) error stop 'reference column'
    do case_number=1,2
      best=-1.; cell=0
      do j=0,nymin1-1
        do i=0,nxmin1-1
          spread=maxval(ps(i:i+1,j:j+1,1,1))-minval(ps(i:i+1,j:j+1,1,1))
          if (case_number==1) spread=1.e6-spread
          if (spread>best) then
            best=spread; cell=[i,j]
          endif
        enddo
      enddo
      print '(a,4(1x,i0))', trim(names(case_number)), reference, cell
      open(newunit=unit_out, file=trim(third)//'/'//trim(names(case_number))//'.input.txt', status='new')
      write(unit_out,'(3(i0,1x))') columns_x, columns_y, nz-1
      do k=1,nwz
        write(unit_out,'(2(1x,es15.8))') akm(k), bkm(k)
      enddo
      do m=1,2
        do j=0,columns_y-1
          do i=0,columns_x-1
            if (i==0) then
              call write_column(unit_out, reference(1), reference(2), m)
            else
              call write_column(unit_out, cell(1)+i-1, cell(2)+j, m)
            endif
          enddo
        enddo
      enddo
      close(unit_out)
      open(newunit=unit_out, file=trim(third)//'/'//trim(names(case_number))//'.output.txt', status='new')
      call observe(unit_out, [reference(1),cell(1),cell(1)+1,reference(1),cell(1),cell(1)+1], &
        [reference(2),cell(2),cell(2),reference(2),cell(2)+1,cell(2)+1], columns_x, &
        real(cell(1)), real(cell(2)))
      close(unit_out)
    enddo
  end subroutine

  subroutine write_column(unit_out, i, j, m)
    integer, intent(in) :: unit_out, i, j, m
    integer :: k
    write(unit_out,'(3(1x,es15.8))') ps(i,j,1,m), tt2(i,j,1,m), td2(i,j,1,m)
    do k=2,nz
      write(unit_out,'(2(1x,es15.8))') tth(i,j,k,m), qvh(i,j,k,m)
    enddo
  end subroutine

  subroutine transform(u, v, w, pv)
    ! rhoh is local to verttransform_ecmwf. The second call of the same routine shows it.
    real, intent(in) :: u(0:nxmax-1,0:nymax-1,nuvzmax), v(0:nxmax-1,0:nymax-1,nuvzmax)
    real, intent(in) :: w(0:nxmax-1,0:nymax-1,nwzmax), pv(0:nxmax-1,0:nymax-1,nuvzmax)
    call verttransform_ecmwf(memory, u, v, w, pv)
    if (.not. allocated(rhoh)) allocate(rhoh(0:nxmin1,0:nymin1,nuvzmax,2), &
      prsh(0:nxmin1,0:nymin1,nuvzmax), pinmconv(0:nxmin1,0:nymin1,nzmax), &
      uvz(0:nxmin1,0:nymin1,nuvzmax), wz(0:nxmin1,0:nymin1,nuvzmax))
    call verttransform_ecmwf_heights(nxmin1, nymin1, tt2(0:nxmin1,0:nymin1,1,memory), &
      td2(0:nxmin1,0:nymin1,1,memory), ps(0:nxmin1,0:nymin1,1,memory), &
      qvh(0:nxmin1,0:nymin1,:,memory), tth(0:nxmin1,0:nymin1,:,memory), prsh, &
      rhoh(:,:,:,memory), pinmconv, uvz, wz)
    if (any(uvz(:,:,1:nz)/=etauvheight(0:nxmin1,0:nymin1,1:nz,memory))) error stop 'heights differ'
  end subroutine

  subroutine observe(unit_out, columns_i, columns_j, width, shift_x, shift_y)
    ! Grid indices of the observed columns, x fastest, and the origin of the query positions.
    integer, intent(in) :: unit_out, columns_i(:), columns_j(:), width
    real, intent(in) :: shift_x, shift_y
    integer :: m, i, j, k, column
    real, allocatable :: gradient(:,:,:,:)
    do m=1,2
      do column=1,size(columns_i)
        i=columns_i(column); j=columns_j(column)
        do k=1,nz
          if (nz>20 .and. k>nmixz+1 .and. k<nz-1) cycle
          write(unit_out,'(a,4(1x,i0),5(1x,es15.8))') 'NODE', m, mod(column-1,width), (column-1)/width, k, &
            height(k), etauvheight(i,j,k,m), rhoh(i,j,k,m), rho(i,j,k,m), drhodz(i,j,k,m)
        enddo
      enddo
    enddo
    if (.not. allocated(part)) then
      allocate(part(1))
      call alloc_interpol
    endif
    memind(1)=1; memind(2)=2; memtime(1)=0; memtime(2)=interval
    ustar=state_ustar; wstar=state_wstar; oli=state_oli
    call sample(unit_out, 'SAMPLE', shift_x, shift_y)
    ! Control, not the original order: the same routines interpolate the quotient of the grid.
    allocate(gradient, source=drhodz)
    drhodz(0:nxmin1,0:nymin1,1:nz,1:2)=drhodz(0:nxmin1,0:nymin1,1:nz,1:2)/rho(0:nxmin1,0:nymin1,1:nz,1:2)
    call sample(unit_out, 'QUOTIENT_FIRST', shift_x, shift_y)
    drhodz=gradient
  end subroutine

  subroutine sample(unit_out, label, shift_x, shift_y)
    ! The sequence of adv_in_pbl (advance_mod.f90:515-552): position and time are fixed at the
    ! first pass, and later passes move only the height.
    integer, intent(in) :: unit_out
    character(len=*), intent(in) :: label
    real, intent(in) :: shift_x, shift_y
    integer :: point, level, k
    real :: x, y, z, rhoa, rhograd
    do point=1,points
      x=shift_x+point_x(point); y=shift_y+point_y(point)
      indzindicator=.true.
      do level=1,levels
        k=level_index(level)
        z=height(k)
        if (k<nz) z=height(k)+level_fraction(level)*(height(k+1)-height(k))
        if (level==1) then
          call init_interpol(point_time(point), x, y, z, 0.)
          call interpol_pbl(point_time(point), x, y, z, 0., 1)
        else
          call find_z_level_meters(z)
          call interpol_pbl_misslev(1)
        endif
        call interpol_pbl_short(z, rhoa, rhograd, 1)
        if (label=='SAMPLE') then
          write(unit_out,'(a,4(1x,i0),6(1x,es15.8))') label, point, level, point_time(point), indz, z, &
            rhoa, rhograd, rhograd/rhoa, drift(rhoa, rhograd), drift(1., rhograd/rhoa)
        else
          write(unit_out,'(a,4(1x,i0),3(1x,es15.8))') label, point, level, point_time(point), indz, z, &
            rhograd, drift(1., rhograd)
        endif
      enddo
    enddo
  end subroutine

  real function drift(rhoa, rhograd)
    ! w/sigma_w after one substep without random forcing, from rest, in a fixed neutral state.
    real, intent(in) :: rhoa, rhograd
    real :: zts
    integer :: nrand
    turbswitch=.true.; cblflag=0; ifine=1; fine=1.; rannumb=0.; nrand=1
    part(1)%turbvel%u=0.; part(1)%turbvel%v=0.; part(1)%turbvel%w=0.; part(1)%icbt=1
    zts=state_z; h=state_h; zeta=zts/h
    call set_z(1, zts)
    call turbulence_pbl(1, nrand, state_dt, zts, rhoa, rhograd, 0)
    drift=part(1)%turbvel%w
  end function
end program
