! Direct driver of the unmodified FLEXPART 11.2 tropopause derivation (#651).
!
! Each group of columns is one small grid. The driver puts the prescribed columns into the module
! fields, as readwind_ecmwf does (level 1 has the 2 m temperature and the humidity of level 2,
! windfields_mod.f90:2449-2450), and calls two original routines:
!
!   getfields_mod::calcpar                        tropopause(:,:,1,n)
!   verttransform_mod::verttransform_ecmwf_heights  heights above ground of the same levels
!
! calcpar is private. The launcher makes its symbol visible in a copy of the verified object.
! The field starts with a value that no column has. A group with keep = 1 starts with the field that
! the group before it left. The second grid row or column that calcpv needs repeats the first cell.
! Wind, stress and heat flux do not enter the tropopause. They are constants that let calcpar finish.
!
! The driver contains no height, minimum-height or lapse-rate formula. It only looks up which level
! has the bits of the result.
!
!   tropopause-oracle <output> <columns>...
program tropopause_oracle
  use com_mod
  use point_mod, only: grid_dx => dx, grid_dy => dy, grid_xlon0 => xlon0, grid_ylat0 => ylat0
  use class_gribfile_mod, only: GRIBFILE_CENTRE_ECMWF
  use windfields_mod
  use getfields_mod, only: alloc_getfields, uuh, vvh
  use verttransform_mod, only: verttransform_ecmwf_heights
  implicit none
  interface
    subroutine calcpar(n) bind(c, name='__getfields_mod_MOD_calcpar')
      integer :: n
    end subroutine calcpar
  end interface
  integer, parameter :: most_x=8, most_y=90, most_levels=140
  real, parameter :: prefill=4321.
  integer :: in, out, file, status
  character(len=512) :: argument
  real, allocatable, dimension(:,:,:) :: rhoh, prsh, pinmconv, uvzlev, wzlev

  call prepare
  call get_command_argument(1, argument); open(newunit=out, file=trim(argument), status='new')
  do file=2,command_argument_count()
    call get_command_argument(file, argument); open(newunit=in, file=trim(argument), status='old')
    do
      call run_group(status)
      if (status/=0) exit
    end do
    close(in)
  end do
  close(out)

contains

  subroutine prepare
    nxmax=most_x; nymax=most_y; nuvzmax=most_levels; nwzmax=most_levels; nzmax=most_levels
    numbnests=0; nxmaxn=0; nymaxn=0; xglobal=.false.; sglobal=.false.; nglobal=.false.
    lcw=.false.; lcwsum=.false.; ipin=0; loutrestart=-1; numthreads=1; nspec=1; maxspec=1
    grid_dx=1.; grid_xlon0=0.; dxconst=1./111200.; dyconst=1./111200.
    DRYDEP=.false.; mdomainfill=0; lsubgrid=0; metdata_format=GRIBFILE_CENTRE_ECMWF
    call alloc_fixedfields
    call alloc_windfields
    call alloc_com
    call alloc_getfields
    allocate(rhoh(0:nxmax-1,0:nymax-1,nuvzmax), prsh(0:nxmax-1,0:nymax-1,nuvzmax), pinmconv(0:nxmax-1,0:nymax-1,nzmax), &
      uvzlev(0:nxmax-1,0:nymax-1,nuvzmax), wzlev(0:nxmax-1,0:nymax-1,nuvzmax))
    sfcstress=0.1; sshf=0.; excessoro=0.; uuh=0.; vvh=0.
    tt2=280.; td2=270.; ps=100000.; tth=250.; qvh=0.  ! cells outside a group stay valid columns
  end subroutine prepare

  subroutine run_group(status)
    integer, intent(out) :: status
    character(len=32) :: name
    integer :: columns_x, columns_y, levels, keep, trace, i, j, k, level
    real :: surface(3)
    real, allocatable :: a(:), b(:), t(:,:,:), q(:,:,:)
    read(in,*,iostat=status) name, columns_x, columns_y, levels, keep, trace
    if (status/=0) return
    backspace(in)
    if (columns_x>most_x .or. columns_y>most_y .or. levels+1>most_levels) error stop 'group too large'
    block
      character(len=160) :: line
      integer :: blank
      read(in,'(a)') line
      blank=len_trim(line)
      read(line(blank-16:blank),'(z8,1x,z8)') grid_ylat0, grid_dy
    end block
    nx=max(columns_x,2); ny=max(columns_y,2); nxfield=nx; nxmin1=nx-1; nymin1=ny-1
    nuvz=levels+1; nwz=nuvz; nz=nuvz
    allocate(a(levels), b(levels), t(levels,0:nx-1,0:ny-1), q(levels,0:nx-1,0:ny-1))
    read(in,'(*(z8,1x))') a
    read(in,'(*(z8,1x))') b
    akz(1)=0.; bkz(1)=1.; akz(2:nuvz)=a; bkz(2:nuvz)=b; aknew=akz; bknew=bkz
    akm=0.; bkm=0.; bkm(1)=1.
    akm(2)=2.*a(1); bkm(2)=2.*b(1)-1.      ! puts the first model level at akz(2), bkz(2)
    do j=0,columns_y-1
      do i=0,columns_x-1
        read(in,'(*(z8,1x))') surface
        read(in,'(*(z8,1x))') t(:,i,j)
        read(in,'(*(z8,1x))') q(:,i,j)
        call set_cell(i, j, surface, t(:,i,j), q(:,i,j))
        if (i==0 .and. columns_x==1) call set_cell(1, j, surface, t(:,i,j), q(:,i,j))
      end do
    end do
    if (columns_y==1) then
      do i=0,nx-1
        call set_cell(i, 1, surface, t(:,min(i,columns_x-1),0), q(:,min(i,columns_x-1),0))
      end do
    end if
    if (keep==0) tropopause=prefill
    call calcpar(1)
    call verttransform_ecmwf_heights(nxmax-1, nymax-1, tt2(:,:,1,1), td2(:,:,1,1), ps(:,:,1,1), qvh(:,:,:,1), &
      tth(:,:,:,1), prsh, rhoh, pinmconv, uvzlev, wzlev)
    do j=0,columns_y-1
      do i=0,columns_x-1
        level=0
        do k=2,nuvz
          if (transfer(uvzlev(i,j,k),0)==transfer(tropopause(i,j,1,1),0)) level=k
        end do
        write(out,'(a,1x,a,2(1x,i0),1x,z8.8,1x,i0)') 'T', trim(name), i, j, tropopause(i,j,1,1), level
        if (trace==1) write(out,'(a,1x,a,2(1x,i0),*(1x,z8.8))') 'Z', trim(name), i, j, uvzlev(i,j,1:nuvz)
      end do
    end do
  end subroutine run_group

  subroutine set_cell(i, j, surface, t, q)
    integer, intent(in) :: i, j
    real, intent(in) :: surface(3), t(:), q(:)
    ps(i,j,1,1)=surface(1); tt2(i,j,1,1)=surface(2); td2(i,j,1,1)=surface(3)
    tth(i,j,1,1)=surface(2); tth(i,j,2:nuvz,1)=t
    qvh(i,j,1,1)=q(1); qvh(i,j,2:nuvz,1)=q
  end subroutine set_cell

end program tropopause_oracle
