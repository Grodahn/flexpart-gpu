! Direct driver of the unmodified FLEXPART 11.2 routines that give a particle its PBL values (#113 P6).
!
! It has no interpolation formula. The driver fills the PBL grids of two analyses, which the original
! derives in calcpar, and calls the routines in the order of advance_mod.f90 (190-198, 515-518):
! init_interpol, interpol_htropo_hmix, interpol_pbl. The fields of the free atmosphere are constant.
! Every real result is written as its binary32 word.
!
!   particle_pbl_oracle <input> <output>
program particle_pbl_oracle
  use par_mod, only: numpf
  use com_mod, only: numbnests, nxmaxn, nymaxn, ipin, loutrestart, lcw, lcwsum, memind, memtime, numthreads, &
    xglobal, sglobal, nglobal, log_interpol, interpolhmix
  use point_mod, only: grid_dx => dx, grid_dy => dy, grid_xlon0 => xlon0, grid_ylat0 => ylat0
  use windfields_mod, only: alloc_windfields, alloc_fixedfields, nxmax, nymax, nuvzmax, nwzmax, nzmax, nx, ny, nz, &
    nxfield, nxmin1, nymin1, nuvz, nwz, nmixz, dxconst, dyconst, height, uu, vv, ww, rho, drhodz, &
    ustar, wstar, oli, hmix, tropopause
  use interpol_mod, only: alloc_interpol, init_interpol, interpol_pbl, interpol_htropo_hmix, ix, jy, ixp, jyp
  use turbulence_mod, only: ust, wst, ol
  implicit none
  integer :: unit_in, unit_out, columns, rows, interval, queries, memory, i, j, k, time
  real :: x, y, tropop, h
  character(len=1024) :: path

  if (numpf/=1 .or. log_interpol .or. interpolhmix) error stop 'unexpected original configuration'
  call get_command_argument(1, path); open(newunit=unit_in, file=trim(path), status='old', action='read')
  call get_command_argument(2, path); open(newunit=unit_out, file=trim(path), status='new', action='write')
  read(unit_in,*) columns, rows, interval
  call prepare_grid
  do memory=1,2
    do j=0,rows-1
      do i=0,columns-1
        read(unit_in,*) ustar(i,j,1,memory), wstar(i,j,1,memory), oli(i,j,1,memory), hmix(i,j,1,memory)
      enddo
    enddo
  enddo
  read(unit_in,*) queries
  do k=1,queries
    read(unit_in,*) time, x, y
    call init_interpol(time, x, y, 10., 0.)
    call interpol_htropo_hmix(tropop, h)
    call interpol_pbl(time, x, y, 10., 0., 1)
    write(unit_out,'(5(i0,1x),4(1x,z8.8))') k, ix, jy, ixp, jyp, ust, wst, ol, h
  enddo
  close(unit_in); close(unit_out)

contains

  subroutine prepare_grid
    numbnests=0; nxmaxn=0; nymaxn=0; ipin=0; loutrestart=-1; lcw=.false.; lcwsum=.false.; numthreads=1
    nx=columns; ny=rows; nxmax=nx; nymax=ny; nxfield=nx; nxmin1=nx-1; nymin1=ny-1
    nuvzmax=3; nwzmax=3; nzmax=3; nuvz=3; nwz=3; nz=3; nmixz=3
    xglobal=.false.; sglobal=.false.; nglobal=.false.
    grid_dx=1.; grid_dy=1.; grid_xlon0=0.; grid_ylat0=0.; dxconst=1./111200.; dyconst=1./111200.
    memind(1)=1; memind(2)=2; memtime(1)=0; memtime(2)=interval
    call alloc_fixedfields
    call alloc_windfields
    call alloc_interpol
    height(1:3)=[0., 1000., 16000.]
    uu=0.; vv=0.; ww=0.; rho=1.; drhodz=0.; tropopause=12000.
  end subroutine prepare_grid
end program particle_pbl_oracle
